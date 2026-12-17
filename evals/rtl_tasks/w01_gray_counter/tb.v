`timescale 1ns / 1ps
module hidden_tb;
    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg        en  = 1'b0;
    wire [3:0] gray;
    integer    errors = 0;
    integer    i;
    reg  [3:0] expected;
    reg  [3:0] previous;

    gray_counter dut (.clk(clk), .rst(rst), .en(en), .gray(gray));

    always #5 clk = ~clk;

    function [3:0] to_gray(input [3:0] value);
        to_gray = value ^ (value >> 1);
    endfunction

    function integer ones(input [3:0] value);
        ones = value[0] + value[1] + value[2] + value[3];
    endfunction

    initial begin
        repeat (2) @(posedge clk);
        #1;
        if (gray !== 4'd0) begin
            $display("FAIL: gray=%b after reset at t=%0t", gray, $time);
            errors = errors + 1;
        end
        rst = 1'b0;
        en  = 1'b1;
        previous = gray;
        for (i = 1; i <= 20; i = i + 1) begin
            @(posedge clk);
            #1;
            expected = to_gray(i[3:0]);
            if (gray !== expected) begin
                $display("FAIL: step %0d gray=%b expected=%b at t=%0t", i, gray, expected, $time);
                errors = errors + 1;
            end
            if (ones(gray ^ previous) != 1) begin
                $display("FAIL: step %0d changed %0d bits at t=%0t", i, ones(gray ^ previous), $time);
                errors = errors + 1;
            end
            previous = gray;
        end
        en = 1'b0;
        repeat (3) @(posedge clk);
        #1;
        if (gray !== previous) begin
            $display("FAIL: value moved while disabled at t=%0t", $time);
            errors = errors + 1;
        end
        rst = 1'b1;
        @(posedge clk);
        #1;
        if (gray !== 4'd0) begin
            $display("FAIL: synchronous reset at t=%0t", $time);
            errors = errors + 1;
        end
        if (errors == 0) $display("PASS: gray_counter");
        $finish;
    end
endmodule
