`timescale 1ns / 1ps
module hidden_tb;
    reg     clk = 1'b0;
    reg     rst = 1'b1;
    reg     din = 1'b0;
    wire    detected;
    integer errors = 0;
    integer i;
    integer hits = 0;
    reg [39:0] stream = 40'b1011_0110_1101_1010_1100_1011_0111_0101_1011_0000;
    reg  [3:0] window;
    reg        expected;

    sequence_detector dut (.clk(clk), .rst(rst), .din(din), .detected(detected));

    always #5 clk = ~clk;

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        window = 4'b0000;
        for (i = 39; i >= 0; i = i - 1) begin
            din = stream[i];
            window = {window[2:0], din};
            expected = (window == 4'b1011);
            #2;
            if (detected !== expected) begin
                $display("FAIL: bit %0d detected=%b expected=%b at t=%0t", 39 - i, detected, expected, $time);
                errors = errors + 1;
            end
            if (expected) hits = hits + 1;
            @(posedge clk);
            #1;
        end
        if (hits < 5) begin
            $display("FAIL: testbench stream has only %0d matches", hits);
            errors = errors + 1;
        end
        // A reset in the middle of a match must forget the history.
        din = 1'b1; @(posedge clk); #1;
        din = 1'b0; @(posedge clk); #1;
        din = 1'b1; rst = 1'b1; @(posedge clk); #1;
        rst = 1'b0;
        #2;
        if (detected !== 1'b0) begin
            $display("FAIL: history survived the reset at t=%0t", $time);
            errors = errors + 1;
        end
        if (errors == 0) $display("PASS: sequence_detector");
        $finish;
    end
endmodule
