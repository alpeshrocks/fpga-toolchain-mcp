`timescale 1ns / 1ps
module hidden_tb;
    reg     clk = 1'b0;
    reg     rst = 1'b1;
    reg     tick = 1'b0;
    wire    red, amber, green;
    integer errors = 0;
    integer i;
    reg [2:0] expected [0:3];

    traffic_light dut (.clk(clk), .rst(rst), .tick(tick), .red(red), .amber(amber), .green(green));

    always #5 clk = ~clk;

    task check(input [2:0] lights, input integer phase);
        begin
            if ({red, amber, green} !== lights) begin
                $display("FAIL: phase %0d shows red=%b amber=%b green=%b, expected %b%b%b at t=%0t",
                         phase, red, amber, green, lights[2], lights[1], lights[0], $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        expected[0] = 3'b100;
        expected[1] = 3'b110;
        expected[2] = 3'b001;
        expected[3] = 3'b010;
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        check(expected[0], 0);
        for (i = 1; i <= 9; i = i + 1) begin
            repeat (2) @(posedge clk);
            #1 check(expected[(i - 1) % 4], i - 1);
            tick = 1'b1;
            @(posedge clk);
            #1 tick = 1'b0;
            check(expected[i % 4], i);
        end
        rst = 1'b1;
        @(posedge clk);
        #1 rst = 1'b0;
        check(expected[0], 0);
        if (errors == 0) $display("PASS: traffic_light");
        $finish;
    end
endmodule
