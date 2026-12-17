module tick_divider (
    input  wire clk,
    input  wire rst,
    output wire tick
);
    // 0..199 fits in eight bits.
    reg [7:0] count;

    assign tick = (count == 8'd199);

    always @(posedge clk) begin
        if (rst || tick)
            count <= 8'd0;
        else
            count <= count + 8'd1;
    end
endmodule
